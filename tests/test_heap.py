"""Real Rattle allocation, byte addressing, mutation and drop."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from rustle.direct import DirectIncremental, encode
from rustle.daemon import Cache
from test_direct import ADAPTER, serialized
from test_libraries import BACKEND


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build Rustle backend and adapter")
class Heap(unittest.TestCase):
    def compile(self, source, o3=False, expected=42, min_stores=2, mappings=1):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
        env.update(RUSTLE_EXTENDED="1", RUSTLE_MIR_ADAPTER=str(Path(ADAPTER).resolve()),
                   RUSTLE_ENGINE="o3" if o3 else "direct", RUSTLE_MIR_OUT="ir.json")
        rustc = ["rustc", "+nightly-2026-11-13", "--edition=2024", "-Cpanic=abort",
                 "-Zmir-opt-level=4", "-Copt-level=3" if o3 else "-Copt-level=0"]
        result = subprocess.run([*rustc, "-Zcodegen-backend=" + str(BACKEND.resolve()), "-o", "app", "-"],
                                input="#![no_main]\n" + source, cwd=directory, env=env,
                                capture_output=True, text=True, timeout=60)
        if expected is None:
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue("Rustle: unsupported" in result.stderr, "missing rejection diagnostic")
            self.assertFalse((directory / "app").exists())
            return
        self.assertEqual(result.returncode, 0, "build failed" if env.get("CI") else result.stderr)
        oracle = subprocess.run([*rustc, "-o", "oracle", "-"], cwd=directory,
                                input=source + "\nfn main(){std::process::exit(entry() as i32)}",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(oracle.returncode, 0, "LLVM reference failed" if env.get("CI") else oracle.stderr)
        for path in ("oracle", "app"):
            self.assertEqual(subprocess.run([directory / path], timeout=5).returncode, expected)
        graph = json.loads((directory / "ir.json").read_text())
        ops = [inst[0] for f in graph["functions"].values() for b in f["blocks"] for inst in b]
        self.assertEqual(ops.count("alloc"), mappings)
        self.assertEqual(ops.count("free"), mappings)
        if mappings:
            self.assertIn("load", ops)
        self.assertGreaterEqual(ops.count("store"), min_stores)
        return graph

    def both(self, source):
        for o3 in (False, True):
            with self.subTest(o3=o3):
                self.compile(source, o3)

    def test_box_overwrite(self):
        self.both("""
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let mut b=Box::new(x);
                *b=y;
                *b ^= 3;
                *b
            }
            pub fn entry()->u8 {work(17,41)}
        """)

    def test_singleton_array_literal(self):
        # The array initializer needs its own temporary even at length one.
        for o3 in (False, True):
            self.compile("pub fn entry() -> u8 { let b=Box::new([42u8]); b[0] }",
                         o3=o3, min_stores=1)

    def test_box_array(self):
        self.both("""
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let mut b=Box::new([x,y]);
                b[0] ^= b[1];
                b[0]
            }
            pub fn entry()->u8 {work(41,3)}
        """)

    def test_resident_heap_patch(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        output = Path(temp.name) / "exe"
        cache = Cache(lambda name, body: body, DirectIncremental(ADAPTER))
        self.addCleanup(cache.targets.clear)
        for value in (41,42):
            source = """
                #[inline(never)] fn work(x:u8)->u8 {
                    let mut b=Box::new(x);
                    *b=b.wrapping_add(1);
                    *b
                }
                pub fn entry()->u8 {work(INPUT)}
            """
            graph = self.compile(source.replace("INPUT", str(value)), expected=value+1)
            stats = cache.build("dev", serialized(graph), output)
            self.assertEqual(subprocess.run([output], timeout=5).returncode, value+1)
            if value == 42:
                self.assertEqual((stats["link"], stats["publish"], stats["reused"]), ("incremental", "patch", 1))

    def test_vec_push_read(self):
        self.both("""
            #[inline(never)] fn work(x:u8,y:u8)->u8 {
                let mut bytes=Vec::new();
                bytes.push(x);
                bytes.push(y);
                bytes[0] ^ bytes[1]
            }
            pub fn entry()->u8 {work(41,3)}
        """)

    def test_vec_write(self):
        self.both("""
            #[inline(never)] fn work(x:u8,y:u8)->u8 {
                let mut v=Vec::new();
                v.push(x);
                v.push(y);
                v[0] ^= 3;
                v[1] = 2;
                v[0] ^ v[1]
            }
            pub fn entry()->u8 {work(43,127)}
        """)

    def test_explicit_drop_then_new_mapping(self):
        source = """
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let mut a=Box::new(x);
                *a ^= 3;
                let saved = *a;
                drop(a);
                let b=Box::new([saved, y]);
                b[0] ^ b[1]
            }
            pub fn entry()->u8 {work(40,1)}
        """
        for o3 in (False, True):
            self.compile(source, o3, mappings=2)

    def test_interleaved_owners_reuse(self):
        source = """
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let a=Box::new(x);
                let mut b=Box::new(y);
                *b ^= *a;
                drop(a);
                let c=Box::new(y);
                *b ^ *c
            }
            pub fn entry()->u8 {work(42,17)}
        """
        for o3 in (False, True):
            graph = self.compile(source, o3)
            code = [i for f in graph["functions"].values() for b in f["blocks"] for i in b]
            self.assertIn(["alloc", 2], code)
            self.assertEqual([i[2] for i in code if i[0] == "store"], [0,1,1,0])

    def test_interleaved_push_and_borrow(self):
        self.both("""
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let mut a=Vec::new();
                a.push(x);
                let mut b=Vec::new();
                b.push(y);
                a.push(b[0]);
                b[0] ^= a[0];
                drop(a);
                b[0]
            }
            pub fn entry()->u8 {work(41,3)}
        """)

    def test_array_repeat_move_and_vec_len(self):
        self.both("""
            #[inline(never)] fn work(x:u8, y:u8)->u8 {
                let mut a=Box::new([x;64]);
                a[63]=y;
                let mut v=Vec::new();
                v.push(a[63]);
                v.push(a[1]);
                drop(a);
                let moved=v;
                moved[0] ^ moved[1] ^ moved.len() as u8
            }
            pub fn entry()->u8 {work(43,3)}
        """)

    def test_explicit_and_implicit_guard_drop(self):
        source = """
            struct Trace<'a>(&'a mut u8);
            impl Drop for Trace<'_> { fn drop(&mut self){*self.0 ^= 1;} }
            struct Add<'a>(&'a mut u8);
            impl Drop for Add<'_> { fn drop(&mut self){*self.0 = self.0.wrapping_add(3);} }
            #[inline(never)] fn work(mut x:u8, mut y:u8)->u8 {
                let a=Trace(&mut x);
                let b=Add(&mut y);
                drop(a);
                drop(b);
                {let _c=Add(&mut x);}
                x ^ y
            }
            pub fn entry()->u8 {work(44,23)}
        """
        for o3 in (False, True):
            self.compile(source, o3, mappings=0, min_stores=0)

    def test_guard_multiple_references(self):
        source = """
            struct Pair<'a>(&'a mut u8, &'a mut u8);
            impl Drop for Pair<'_> {
                fn drop(&mut self) {
                    *self.0 ^= *self.1;
                    *self.1 = self.1.wrapping_add(1);
                }
            }
            #[inline(never)] fn work(mut x:u8, mut y:u8)->u8 {
                let pair=Pair(&mut x, &mut y);
                drop(pair);
                x ^ y
            }
            pub fn entry()->u8 {work(41,1)}
        """
        for o3 in (False, True):
            self.compile(source, o3, mappings=0, min_stores=0)

    def test_reject_escaping_or_unchecked_data(self):
        for body in (
            "let b = Box::new(42u8); Box::into_raw(b).addr() as u8",
            "let a=Box::new([0u8;4096]); let b=Box::new(1u8); a[0] ^ *b",
            "let b=Box::new(42u8); let x=*b; std::mem::forget(b); x",
            "struct G<'a>(&'a mut u8); impl Drop for G<'_> {fn drop(&mut self) {"
            "*self.0=std::hint::black_box(42);}} let mut x=0; drop(G(&mut x)); x",
            "let mut v = Vec::new(); v.push(42u8); v[1]",
            "let mut v = Vec::new(); v.push(42u8); v.capacity() as u8",
        ):
            with self.subTest(body=body):
                self.compile("pub fn entry()->u8 {" + body + "}", expected=None)

    def test_heap_operand_checks(self):
        for code in (
            [["alloc", 4097], ["free"]],
            [["alloc", 1], ["store", 0, 1], ["free"]],
            [["alloc", 1], ["load", 0, 0], ["free"]],
            [["alloc", 1], ["alloc", 1], ["free"]],
            [["alloc", 1]],
            [["free"]],
        ):
            with self.assertRaises(ValueError):
                encode(dict(version=1,entry="entry",functions={"entry":dict(
                    args=0,locals=["u8"],blocks=[[*code, ["return",0]]])}))
